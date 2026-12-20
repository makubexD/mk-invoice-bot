"""Derive a bank account from the four answers of "Nueva cuenta" (E-D748, R-A34)."""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Collection, Mapping, Sequence
from typing import Any, Literal

from invoicebot.kernel.config import ErpConfig
from invoicebot.modules.bank.names import fold, statement_file_name
from invoicebot.modules.bank.settings import DEFAULT_FILE_NAME, BankAccount

_BANK_NAME_MAX = 30
_CURRENCY_SUFFIX = {"PEN": "-S", "USD": "-D"}
_CURRENCY_FOLDER = {"PEN": "SOLES", "USD": "DOLARES"}
_NOT_ALNUM = re.compile(r"[^a-z0-9]+")
_ASCII_ALNUM = re.compile(r"[a-z0-9]")

Account = BankAccount | Mapping[str, Any]


def bank_name_fits(text: str) -> bool:
    """Whether ``text`` is a bank name of 1 to 30 characters, no slash and an ASCII letter or digit."""
    collapsed = " ".join(text.split())
    return (
        1 <= len(collapsed) <= _BANK_NAME_MAX
        and "/" not in collapsed
        and not any(unicodedata.category(char).startswith("C") for char in collapsed)
        and _ASCII_ALNUM.search(fold(collapsed)) is not None
    )


def _free_code(base: str, taken: set[str]) -> str:
    if base not in taken:
        return base
    number = 2
    while f"{base}{number}" in taken:
        number += 1
    return f"{base}{number}"


def _first_matching(others: Sequence[Mapping[str, Any]], field: str, value: str) -> str | None:
    """The first account's spelling of ``field`` equal to ``value`` by casefold."""
    return next(
        (
            str(account.get(field, ""))
            for account in others
            if str(account.get(field, "")).casefold() == value.casefold()
        ),
        None,
    )


def _folder_secret(
    others: Sequence[Mapping[str, Any]], bank_folder: str, passwords: Collection[str]
) -> str | None:
    """The one password secret the accounts of ``bank_folder`` name, when the server holds it."""
    named = {
        str(account["password_secret"])
        for account in others
        if str(account.get("bank_folder", "")).casefold() == bank_folder.casefold()
        and account.get("password_secret")
    }
    if len(named) != 1:
        return None
    (secret,) = named
    return secret if secret in passwords else None


def new_account(  # noqa: PLR0913  # the plan fixes this signature (E-D748)
    *,
    bank: str,
    currency: Literal["PEN", "USD"],
    last4: str,
    first_month: str,
    others: Sequence[Mapping[str, Any]],
    taken_codes: Collection[str],
    passwords: Collection[str],
) -> dict[str, str]:
    """Derive the account fields from the bank, currency, last four and first month (E-D748)."""
    cleaned = " ".join(bank.split())
    folded = fold(cleaned)
    slug = _NOT_ALNUM.sub("", folded)
    taken = {str(account.get("code", "")) for account in others} | set(taken_codes)
    code = _free_code(f"{slug[:3].upper()}{_CURRENCY_SUFFIX[currency]}", taken)

    same_currency = [account for account in others if account.get("currency") == currency]
    name = cleaned
    if any(str(account.get("name", "")).casefold() == cleaned.casefold() for account in same_currency):
        name = f"{cleaned} {last4}"
    sheet_code = cleaned.upper()
    if any(
        str(account.get("sheet_code", "")).casefold() == sheet_code.casefold() for account in same_currency
    ):
        sheet_code = f"{sheet_code} {last4}"

    bank_folder = _first_matching(others, "bank_folder", cleaned) or cleaned
    currency_folder = (
        _first_matching(
            [
                account
                for account in others
                if str(account.get("bank_folder", "")).casefold() == bank_folder.casefold()
            ],
            "currency_folder",
            _CURRENCY_FOLDER[currency],
        )
        or _CURRENCY_FOLDER[currency]
    )

    account = {
        "code": code,
        "name": name,
        "currency": currency,
        "last4": last4,
        "first_month": first_month,
        "sheet_code": sheet_code,
        "bank_folder": bank_folder,
        "currency_folder": currency_folder,
    }
    secret: str | None = f"bank_{_NOT_ALNUM.sub('_', folded).strip('_')}"
    if secret not in passwords:
        secret = _folder_secret(others, bank_folder, passwords)
    if secret is not None and secret in passwords:
        account["password_secret"] = secret
    return account


def example_file_name(account: Account, erp: ErpConfig) -> str:
    """The example statement name for the account's ``first_month``, using ``bank.file_name`` (E-D748)."""
    model = account if isinstance(account, BankAccount) else BankAccount.model_validate(account)
    pattern = erp.modules.get("bank", {}).get("file_name") or DEFAULT_FILE_NAME
    year, month = model.first
    return statement_file_name(model, year, month, pattern)
