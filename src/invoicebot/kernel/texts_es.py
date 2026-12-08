"""The kernel's Spanish text catalog (R-K5), and the ids of its buttons, words and Menú description."""

from invoicebot.kernel.text_check import LABEL, MENU_DESCRIPTION, VALUE_WORD
from invoicebot.kernel.texts import Catalog

#: R-G26: what the file question calls the file, and its answer buttons.
BUTTON_ATTACH_HERE = "K-112"
BUTTON_IS_INVOICE = "K-113"
BUTTON_ATTACH = "K-114"
BUTTON_DISCARD = "K-115"
FILE_PHOTO = "K-513"
FILE_OTHER = "K-514"
#: The words of an area list.
NO_AREAS = "K-511"
AND = "K-512"
#: Describes ``ayuda`` in the Menú of a database person with no module commands (R-K15).
AYUDA_MENU_DESCRIPTION = "K-515"

KERNEL = Catalog(
    "K-",
    {
        "K-001": "No pude completar eso. Ya quedó registrado el error; intenta de nuevo en un momento.",
        "K-002": "No tienes acceso a {area}.",
        "K-003": "Este enlace ya no sirve. Pide uno nuevo al administrador.",
        "K-004": "Saliste de {area}.",
        "K-005": "Aquí puedes usar: {commands}.",
        "K-006": "Aún no tienes áreas. Pide acceso al administrador.",
        "K-007": "Hola, {name}. Ya puedes usar el bot: {commands}.",
        "K-008": "Hola, {name}. Ya estás en el bot, con {areas}. Aún no hay comandos para esas áreas.",
        "K-009": "Aún no hay comandos para {areas}.",
        "K-010": "Estás en {area}. ¿Qué hago con {file}?",
        "K-011": "¿Adjunto {file} a {record}?",
        "K-017": "Gracias. Pedí permiso al administrador; si lo aprueba, te escribiré.",
        BUTTON_ATTACH_HERE: "Adjuntar aquí",
        BUTTON_IS_INVOICE: "Es una factura",
        BUTTON_ATTACH: "Adjuntar",
        BUTTON_DISCARD: "Descartar",
        NO_AREAS: "sin áreas",
        AND: "y",
        FILE_PHOTO: "la foto",
        FILE_OTHER: "el archivo",
        AYUDA_MENU_DESCRIPTION: "Ver qué puedes hacer",
    },
    title="General",
    kinds={
        BUTTON_ATTACH_HERE: LABEL,
        BUTTON_IS_INVOICE: LABEL,
        BUTTON_ATTACH: LABEL,
        BUTTON_DISCARD: LABEL,
        NO_AREAS: VALUE_WORD,
        AND: VALUE_WORD,
        FILE_PHOTO: VALUE_WORD,
        FILE_OTHER: VALUE_WORD,
        AYUDA_MENU_DESCRIPTION: MENU_DESCRIPTION,
    },
    samples={
        "area": ("el área en la que estás", "Gastos"),
        "areas": ("las áreas de la persona", "Ventas y Compras"),
        "commands": ("los comandos que puede usar", "/gastos, /catalogo"),
        "file": ("el archivo recibido", "la foto"),
        "name": ("el nombre de la persona", "Ana"),
        "record": ("el registro abierto", "12_Taller"),
    },
)
