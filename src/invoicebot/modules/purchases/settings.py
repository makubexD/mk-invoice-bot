"""What ``modules.purchases`` and /admin say about purchases (mvp2b spec §3)."""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from invoicebot.kernel.config import ErpConfig
from invoicebot.kernel.numbers import DEFAULT_PREFIX, Prefix, host_prefix
from invoicebot.modules.bank import api as bank_api

#: Keys other sections hold; a copy under ``modules.purchases`` would be a second home for them.
_ELSEWHERE = {"accounts": "modules.bank", "number_prefix": "modules.sales"}


class PurchasesSettings(BaseModel):
    """The /admin settings, the series prefix shared with sales and the company's accounts."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    default_account: str | None = None
    unanswered_hours: int = Field(24, ge=1, le=168)
    number_prefix: Prefix = DEFAULT_PREFIX
    accounts: tuple[bank_api.AccountFacts, ...] = ()
    #: ``(assembly service, assembled product)`` catalog ids (R-Q69).
    assembly: tuple[tuple[str, str], ...] = ()


def missing_keys(erp: ErpConfig) -> list[str]:
    """The keys of ``erp.yaml`` purchases cannot work without (R-Q2)."""
    needed = {"operations_folder_id": erp.operations_folder_id, "mail": erp.mail}
    return [key for key, value in needed.items() if not value]


def purchases_section(erp: ErpConfig) -> dict[str, Any]:  # the host file's YAML
    """What the model checks: ``modules.purchases`` with the series prefix and the bank's accounts.

    Raises:
        ValueError: the section holds a key that belongs to another one.
    """
    section = erp.modules.get("purchases", {})
    for key, home in _ELSEWHERE.items():
        if key in section:
            raise ValueError(f"{key} belongs in {home}, not modules.purchases")
    return {**section, "number_prefix": host_prefix(erp), "accounts": bank_api.host_accounts(erp)}
