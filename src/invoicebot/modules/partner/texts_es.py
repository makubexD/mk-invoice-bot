"""The partner module's Spanish texts: its ``PD-`` catalog (specs/erp/partner)."""

from invoicebot.kernel.text_check import LABEL, MENU_DESCRIPTION, VALUE_WORD
from invoicebot.kernel.texts import Catalog

#: Each constant below holds the id of its text, read from the effective texts (R-A3).
TITLE = "PD-001"
MENU = "PD-002"
HELLO = "PD-010"
OPERATIONS = "PD-011"
CATALOG = "PD-012"
NO_OPERATIONS = "PD-013"
NO_PRODUCTS = "PD-014"
OWNER_ONLY = "PD-070"

OPERATIONS_BUTTON = "PD-101"
CATALOG_BUTTON = "PD-102"
BACK = "PD-103"
MORE = "PD-104"

PARTNER = Catalog(
    "PD-",
    {
        "PD-001": "Colaborador",
        "PD-002": "Operaciones y catálogo de tu empresa",
        "PD-010": "Hola {name}. Tu escritorio de {company}:",
        "PD-011": "Operaciones de {company}:\n{lines}",
        "PD-012": "Catálogo (solo lectura):\n{lines}",
        "PD-013": "Aún no tienes operaciones asignadas.",
        "PD-014": "No hay productos.",
        "PD-070": "Eso lo hace el dueño: {action}.",
        "PD-101": "Operaciones",
        "PD-102": "Catálogo",
        "PD-103": "Volver",
        "PD-104": "Más",
    },
    title="Colaborador",
    kinds={
        "PD-001": VALUE_WORD,
        "PD-002": MENU_DESCRIPTION,
        "PD-101": LABEL,
        "PD-102": LABEL,
        "PD-103": LABEL,
        "PD-104": LABEL,
    },
    samples={
        "name": ("el nombre de la persona", "Pablo Ejemplo"),
        "company": ("el nombre de la empresa", "Hosteleria Ejemplo SL"),
        "action": ("lo que solo hace el dueño", "aprobar"),
        "PD-011.lines": ("las operaciones de la empresa", "OP-2026-007 · Cliente 501"),
        "PD-012.lines": ("los productos con su costo", "Producto Ejemplo · S/ 10.00"),
    },
)
