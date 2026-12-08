"""The receipts module's texts: the names of its two settings (R-U2)."""

from invoicebot.kernel.texts import Catalog

FOLDER_LABEL = "RC-001"
SHEET_LABEL = "RC-002"

RECEIPTS = Catalog(
    "RC-",
    {
        FOLDER_LABEL: "Carpeta de recibos",
        SHEET_LABEL: "Hoja de recibos",
    },
    title="Recibos",
)
