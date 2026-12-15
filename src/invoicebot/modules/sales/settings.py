"""What ``modules.sales`` and /admin say about quotations (mvp2b spec §3)."""

from __future__ import annotations

from collections.abc import Mapping
from decimal import Decimal
from string import Formatter
from typing import Annotated, Any, Self

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, field_validator, model_validator

from invoicebot.kernel.config import ErpConfig, GoogleId
from invoicebot.kernel.numbers import DEFAULT_PREFIX, Prefix
from invoicebot.kernel.untrusted import has_unsafe_char
from invoicebot.modules.bank import api as bank_api
from invoicebot.modules.expenses import api as expenses_api
from invoicebot.modules.sales.proforma import DEFAULT_NAME

#: The language of the template every quotation can use (R-Q30).
DEFAULT_LANGUAGE = "es"
#: The most days a quotation may be valid (R-Q34).
VALIDITY_MAX = 90
Language = Annotated[str, StringConstraints(pattern=r"^[a-z]{2}$")]


class SalesSettings(BaseModel):
    """The templates of the host file, the /admin settings and what a payment is recorded with."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    proforma_templates: dict[Language, GoogleId]
    proforma_tab: str = Field(min_length=1, max_length=100)
    #: The file name of a version, ``{number}`` and ``{version}`` filled in (the PDF adds ``.pdf``).
    proforma_name: str = Field(DEFAULT_NAME, min_length=1, max_length=100)
    number_prefix: Prefix = DEFAULT_PREFIX
    validity_days: int = Field(2, ge=1, le=VALIDITY_MAX)
    margin_pct: Decimal = Field(Decimal(10), ge=0, le=1000)
    default_account: str | None = None
    accounts: tuple[bank_api.AccountFacts, ...] = ()
    #: Expenses' own: the book a payment is written in and how it names cash (R-Q17, R-Q41).
    book: expenses_api.BookSettings | None = None
    cash_sheet_code: str = "Efectivo"

    @field_validator("proforma_name")
    @classmethod
    def _name_pattern(cls, pattern: str) -> str:
        parts = list(Formatter().parse(pattern))
        fields = [(name, spec, conv) for _, name, spec, conv in parts if name is not None]
        if sorted(fields) != [("number", "", None), ("version", "", None)]:
            raise ValueError("proforma_name takes {number} once and {version} once, nothing else")
        literal = "".join(text for text, *_ in parts)
        if has_unsafe_char(literal) or any(char in literal for char in "/\\{}"):
            raise ValueError("proforma_name holds a character a file name cannot")
        return pattern

    @model_validator(mode="after")
    def _spanish_template(self) -> Self:
        if DEFAULT_LANGUAGE not in self.proforma_templates:
            raise ValueError(f"proforma_templates needs {DEFAULT_LANGUAGE!r}")
        return self

    def usual_account(self) -> bank_api.AccountFacts | None:
        """``default_account`` while it is active, else the first active USD account (§3)."""
        active = [account for account in self.accounts if account.active]
        chosen = next((a for a in active if a.code == self.default_account), None)
        return chosen or next((a for a in active if a.currency == "USD"), None)


def missing_keys(erp: ErpConfig) -> list[str]:
    """The keys of ``erp.yaml`` quotations cannot work without (R-Q2)."""
    section: Mapping[str, Any] = erp.modules.get("sales", {})
    needed = {
        "operations_folder_id": erp.operations_folder_id,
        "mail": erp.mail,
        f"modules.sales.proforma_templates.{DEFAULT_LANGUAGE}": (section.get("proforma_templates") or {}).get(
            DEFAULT_LANGUAGE
        ),
        "modules.sales.proforma_tab": section.get("proforma_tab"),
    }
    return [key for key, value in needed.items() if not value]


def sales_section(erp: ErpConfig) -> dict[str, Any]:  # the host file's YAML
    """What the model checks: ``modules.sales`` with the bank's accounts and the expenses book.

    Raises:
        ValueError: the section holds accounts of its own.
    """
    section = erp.modules.get("sales", {})
    if "accounts" in section:
        raise ValueError("accounts belong in modules.bank, not modules.sales")
    return {**section, **expenses_api.income_facts(erp), "accounts": bank_api.host_accounts(erp)}
