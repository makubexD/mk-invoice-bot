"""The receipts module's section of ``erp.yaml``: the Google account, the folder and the sheet (R-U2)."""

from __future__ import annotations

from typing import Self

from pydantic import BaseModel, ConfigDict, Field

from invoicebot.kernel.config import ErpConfig
from invoicebot.kernel.storage import SheetTab

NAME = "receipts"
#: Row 1 of the tab: the sheet sink's key column and its columns, in order (R-U2, R-U5). Typed again
#: here because a module may not import capture; ``test_wiring_receipts`` keeps the two equal.
HEADER = (
    "Clave",
    "Persona",
    "Fecha",
    "RUC",
    "Razón social",
    "Tipo",
    "Serie-Número",
    "Base",
    "IGV",
    "Total",
    "Estado SUNAT",
    "Foto",
    "PDF",
)
#: A Drive or Sheets id, as capture's sinks accept it.
_GOOGLE_ID = r"^[A-Za-z0-9_-]{10,200}$"


class ReceiptSheet(BaseModel):
    """The spreadsheet and tab the receipts' rows go to (R-U5)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    spreadsheet_id: str = Field(pattern=_GOOGLE_ID)
    #: A tab picked from the file itself, so Sheets has already accepted the name.
    #: Checked here too: a value typed in ``erp.yaml`` must fail at startup, not on each receipt.
    tab: SheetTab


class ReceiptSettings(BaseModel):
    """``modules.receipts``: ``account`` is the owner's Google account that files the receipts (R-U2)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    account: str = Field(pattern=r"^[a-z0-9_]+$")
    folder_id: str = Field(pattern=_GOOGLE_ID)
    sheet: ReceiptSheet

    @classmethod
    def from_erp(cls, erp: ErpConfig) -> Self:
        """Return the validated section.

        Raises:
            ValueError: ``modules.receipts`` is missing or does not pass this model.
        """
        if NAME not in erp.modules:
            raise ValueError("erp.yaml has no modules.receipts section")
        return cls.model_validate(erp.modules[NAME])
