"""The sales module's Spanish texts: its ``VE-`` catalog (mvp2b spec §5)."""

from invoicebot.kernel.text_check import LABEL, MENU_DESCRIPTION
from invoicebot.kernel.texts import Catalog

SALES = Catalog(
    "VE-",
    {
        "VE-001": "Hola {name}. ¿Qué hacemos?",
        "VE-101": "Nueva cotización",
        "VE-102": "Mis cotizaciones",
        "VE-103": "Cotizaciones",
        "VE-104": "Por cobrar ({n})",
        "VE-105": "Catálogo",
        "VE-106": "Salir",
        "VE-109": "Cotizaciones a clientes y cobros",
        "VE-530": "Prefijo de número",
        "VE-531": "Días de validez",
        "VE-532": "Margen sugerido",
        "VE-533": "Cuenta habitual",
        "VE-534": "El prefijo son de 1 a 8 letras o números.",
        "VE-535": "La validez va de 1 a 90 días.",
        "VE-536": "El margen va de 0 a 1000 %.",
    },
    title="Ventas",
    kinds={
        **dict.fromkeys(("VE-101", "VE-102", "VE-103", "VE-104", "VE-105", "VE-106"), LABEL),
        **dict.fromkeys(("VE-530", "VE-531", "VE-532", "VE-533"), LABEL),
        "VE-109": MENU_DESCRIPTION,
    },
    samples={"name": ("nombre de la persona", "Daniel"), "n": ("cuántas", "3")},
)
