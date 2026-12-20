"""The tax module's section of ``erp.yaml``: the Drive folder and the first month (R-TX11)."""

from __future__ import annotations

from typing import Self

from pydantic import BaseModel, ConfigDict, Field

from invoicebot.kernel.config import ErpConfig, FolderId

_FIRST_MONTH_PATTERN = r"^20\d\d-(0[1-9]|1[0-2])$"


class TaxSettings(BaseModel):
    """The ``modules.tax`` section: the Drive folder and the first month kept."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    folder_id: FolderId
    first_month: str = Field(default="2026-01", pattern=_FIRST_MONTH_PATTERN)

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
