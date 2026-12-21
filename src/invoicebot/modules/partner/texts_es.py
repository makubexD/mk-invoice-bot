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
COMPANIES = "PD-090"
COMPANY_CARD = "PD-091"
EMAIL_TAKEN = "PD-092"
OPERATION_CREATED = "PD-093"
ASK_NAME = "PD-094"
ASK_EMAIL = "PD-095"
ASK_CUSTOMER = "PD-096"
BAD_NAME = "PD-097"
BAD_EMAIL = "PD-098"
BAD_SEARCH = "PD-099"

OPERATIONS_BUTTON = "PD-101"
CATALOG_BUTTON = "PD-102"
BACK = "PD-103"
MORE = "PD-104"
NEW_COMPANY_BUTTON = "PD-105"
ADD_EMAIL_BUTTON = "PD-106"
REMOVE_EMAIL_BUTTON = "PD-107"
RENAME_BUTTON = "PD-108"
DEACTIVATE_BUTTON = "PD-109"
ASSIGN_BUTTON = "PD-110"
NO_COMPANIES = "PD-111"
NO_CUSTOMERS = "PD-112"
CHOOSE_CUSTOMER = "PD-113"
CHOOSE_EMAIL = "PD-114"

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
        "PD-090": "Empresas colaboradoras:\n{lines}",
        "PD-091": "{name}\nCorreos: {list}",
        "PD-092": "Ese correo ya está en uso.",
        "PD-093": "Operación {number} creada para {customer}.",
        "PD-094": "Escribe el nombre de la empresa.",
        "PD-095": "Escribe el correo que quieres añadir.",
        "PD-096": "Escribe parte del nombre del cliente.",
        "PD-097": "El nombre debe tener entre 1 y 80 caracteres.",
        "PD-098": "Ese correo no es válido.",
        "PD-099": "La búsqueda debe tener entre 1 y 60 caracteres.",
        "PD-101": "Operaciones",
        "PD-102": "Catálogo",
        "PD-103": "Volver",
        "PD-104": "Más",
        "PD-105": "Nueva empresa",
        "PD-106": "Añadir correo",
        "PD-107": "Quitar correo",
        "PD-108": "Cambiar nombre",
        "PD-109": "Desactivar",
        "PD-110": "Asignar operación",
        "PD-111": "Aún no hay empresas colaboradoras.",
        "PD-112": "No se encontró ningún cliente.",
        "PD-113": "Elige un cliente:",
        "PD-114": "Elige el correo a quitar:",
    },
    title="Colaborador",
    kinds={
        "PD-001": VALUE_WORD,
        "PD-002": MENU_DESCRIPTION,
        "PD-101": LABEL,
        "PD-102": LABEL,
        "PD-103": LABEL,
        "PD-104": LABEL,
        "PD-105": LABEL,
        "PD-106": LABEL,
        "PD-107": LABEL,
        "PD-108": LABEL,
        "PD-109": LABEL,
        "PD-110": LABEL,
    },
    samples={
        "name": ("el nombre de la persona", "Pablo Ejemplo"),
        "company": ("el nombre de la empresa", "Hosteleria Ejemplo SL"),
        "action": ("lo que solo hace el dueño", "aprobar"),
        "number": ("el número de la operación", "OP-2026-007"),
        "customer": ("el nombre del cliente", "Cliente Ejemplo S.A.C."),
        "PD-011.lines": ("las operaciones de la empresa", "OP-2026-007 · Cliente 501"),
        "PD-012.lines": ("los productos con su costo", "Producto Ejemplo · S/ 10.00"),
        "PD-090.lines": (
            "las empresas con sus personas y correos",
            "Hosteleria Ejemplo SL · 2 personas · 2 correos",
        ),
        "PD-091.name": ("el nombre de la empresa", "Hosteleria Ejemplo SL"),
        "PD-091.list": (
            "los correos de la empresa",
            "pablo@ejemplo.test, marta@ejemplo.test",
        ),
    },
)
