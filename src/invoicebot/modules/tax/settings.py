"""The tax module's section of ``erp.yaml``: the Drive folder and the first month (R-TX11)."""

from __future__ import annotations

from typing import Self

from pydantic import BaseModel, ConfigDict, Field, field_validator

from invoicebot.kernel.config import ErpConfig, FolderId
from invoicebot.kernel.mail_address import is_mail_address

_FIRST_MONTH_PATTERN = r"^20\d\d-(0[1-9]|1[0-2])$"
_DEFAULT_WORDS = "Impuesto"
_DEFAULT_PAYMENT_NAME = "Pago impuestos SUNAT"
_NAME_MAX_CHARS = 80


def _items(text: str) -> tuple[str, ...]:
    """Split a comma-separated setting into its non-blank items."""
    return tuple(item.strip() for item in text.split(",") if item.strip())


def _is_domain(text: str) -> bool:
    name = text.removeprefix("@")
    return text.startswith("@") and "." in name and is_mail_address(f"x{text}")


class TaxSettings(BaseModel):
    """The ``modules.tax`` section: the Drive folder and the first month kept."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    folder_id: FolderId
    first_month: str = Field(default="2026-01", pattern=_FIRST_MONTH_PATTERN)
    mail_senders: str = ""
    mail_subject_words: str = _DEFAULT_WORDS
    payment_name: str = Field(default=_DEFAULT_PAYMENT_NAME, min_length=1, max_length=_NAME_MAX_CHARS)

    @field_validator("mail_senders")
    @classmethod
    def _senders_are_addresses(cls, value: str) -> str:
        for item in _items(value.lower()):
            if not (is_mail_address(item) or _is_domain(item)):
                raise ValueError("mail_senders holds bare addresses or @domains, separated by commas")
        return ", ".join(_items(value.lower()))

    @field_validator("mail_subject_words")
    @classmethod
    def _words_are_kept(cls, value: str) -> str:
        return ", ".join(_items(value))

    @property
    def senders(self) -> tuple[str, ...]:
        """The accountant's addresses and ``@domain`` forms, lower case (R-TX13)."""
        return _items(self.mail_senders)

    @property
    def subject_words(self) -> tuple[str, ...]:
        """The words a tax mail's subject may carry, lower case (R-TX13)."""
        return tuple(word.lower() for word in _items(self.mail_subject_words))

    def sender_ok(self, address: str) -> bool:
        """Whether ``address`` is one of the senders or in one of the domains (R-TX13)."""
        address = address.strip().lower()
        return any(
            address == item or (item.startswith("@") and address.endswith(item)) for item in self.senders
        )

    @property
    def first(self) -> tuple[int, int]:
        """The first month kept, as ``(year, month)``."""
        year, month = self.first_month.split("-")
        return int(year), int(month)

    @classmethod
    def from_erp(cls, erp: ErpConfig) -> Self:
        """Validate ``modules.tax``.

        Raises:
            ValueError: the section is missing.
            pydantic.ValidationError: the section has an unknown key or a bad value.
        """
        section = erp.modules.get("tax")
        if section is None:
            raise ValueError("modules.tax is missing")
        return cls.model_validate(section)
