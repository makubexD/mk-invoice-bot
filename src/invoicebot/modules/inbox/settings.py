"""The inbox's section of ``erp.yaml``: the mail-invoice switch and its limits (R-I14, R-I21)."""

from __future__ import annotations

from typing import Self

from pydantic import BaseModel, ConfigDict, Field

from invoicebot.kernel.config import ErpConfig

MIB = 1024 * 1024
#: The days the look-back reads (R-I20); the list's own window (R-I6, the ``inbox_open`` view) is the same 30.
LOOK_BACK_DAYS = 30


class InboxSettings(BaseModel):
    """The ``modules.inbox`` section. Everything is off or at its default when the section is missing."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    mail_invoices: bool = False
    max_pdfs_per_mail: int = Field(default=3, ge=1, le=10)
    max_reads_per_day: int = Field(default=40, ge=0, le=500)
    max_reads_per_sender_per_day: int = Field(default=8, ge=1, le=500)
    max_registered_per_day: int = Field(default=10, ge=0, le=100)
    max_pdf_bytes: int = Field(default=5 * MIB, ge=64 * 1024, le=50 * MIB)

    @classmethod
    def from_erp(cls, erp: ErpConfig) -> Self:
        """Validate ``modules.inbox``; a missing section gives the defaults.

        Raises:
            pydantic.ValidationError: the section has an unknown key or a bad value.
        """
        return cls.model_validate(erp.modules.get("inbox", {}))
